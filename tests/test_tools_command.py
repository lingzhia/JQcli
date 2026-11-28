"""tools 子命令（自定义库检查/预览/配置/上传）的单元测试。

运行：python3 -m pytest tests/test_tools_command.py -q
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cli.commands import tools as tools_cmd  # noqa: E402
from core import jqtools  # noqa: E402


def _args(**kwargs):
    base = {"json": False, "mask": False, "set_values": None, "dry_run": False}
    base.update(kwargs)
    return argparse.Namespace(**base)


def _setup_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("JQCLI_HOME", str(home))
    return home


def _seed_config(home, text):
    path = home / "config.ini"
    path.write_text(text, encoding="utf-8")
    return path


def _fake_libdir(monkeypatch, tmp_path):
    """造一个最小 jqtools 目录，避免测试依赖仓库里的真实文件。"""
    libdir = tmp_path / "jqtools"
    libdir.mkdir()
    (libdir / "jqtool.py").write_text(
        'TRADE_MODE = "off"\n'
        'FEISHU_APP_ID = ""\n'
        'FEISHU_APP_SECRET = ""\n'
        'FEISHU_RECEIVE_ID = ""\n'
        'FEISHU_RECEIVE_ID_TYPE = "chat_id"\n',
        encoding="utf-8",
    )
    (libdir / jqtools.VENDORS[0].filename).write_text(
        'QMT_SERVER = ""\nAPI_KEY = ""\nQMT_ACCOUNT = ""\n', encoding="utf-8"
    )
    monkeypatch.setenv(jqtools.LIBRARY_DIR_ENV, str(libdir))
    return libdir


# ===== 缺口统计 =====

def test_gap_count_zero_when_everything_ready(monkeypatch, tmp_path):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    status = jqtools.describe_status()
    plan = jqtools.plan_uploads()
    assert tools_cmd._gap_count(status, plan) == 0


def test_gap_count_counts_missing_items_and_files(monkeypatch, tmp_path):
    home = _setup_home(monkeypatch, tmp_path)
    libdir = _fake_libdir(monkeypatch, tmp_path)
    _seed_config(home, "[jqtools]\nfeishu = true\n")
    status = jqtools.describe_status()
    plan = jqtools.plan_uploads()
    gaps = tools_cmd._gap_count(status, plan)
    # 飞书 3 项必填缺失（receive_id_type 有默认值）
    assert gaps == 3


def test_gap_count_flags_missing_library_dir(monkeypatch, tmp_path):
    _setup_home(monkeypatch, tmp_path)
    monkeypatch.setenv(jqtools.LIBRARY_DIR_ENV, str(tmp_path / "nope"))
    status = jqtools.describe_status()
    assert tools_cmd._gap_count(status, jqtools.plan_uploads()) == 1


# ===== check =====

def test_check_ready_returns_zero(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    assert tools_cmd.run_tools_check(_args()) == 0
    out = capsys.readouterr().out
    assert "就绪" in out
    assert "日志同步" in out


def test_check_reports_gap_and_exits_one(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    _seed_config(home, "[jqtools]\nfeishu = true\n")
    assert tools_cmd.run_tools_check(_args()) == 1
    out = capsys.readouterr().out
    assert "发现" in out
    assert "feishu_app_id" in out
    assert "jqcli tools config" in out


def test_check_json_shape(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    assert tools_cmd.run_tools_check(_args(json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["gaps"] == 0
    assert payload["library_dir_exists"] is True
    assert len(payload["features"]) == len(jqtools.FEATURES)
    assert [item["target"] for item in payload["plan"]] == [jqtools.BASE_LIBRARY]


# ===== show =====

def test_show_prints_constants_in_plain_text(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    _seed_config(home, "[jqtools]\nfeishu = true\nfeishu_app_id = cli_demo\n"
                      "feishu_app_secret = sk_live_secret\nfeishu_receive_id = oc_demo\n")
    assert tools_cmd.run_tools_show(_args()) == 0
    out = capsys.readouterr().out
    assert "FEISHU_APP_ID = 'cli_demo'" in out
    assert "sk_live_secret" in out
    assert "jqtrade" not in out


def test_show_mask_hides_secret(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    _seed_config(home, "[jqtools]\nfeishu = true\nfeishu_app_secret = sk_live_secret\n")
    assert tools_cmd.run_tools_show(_args(mask=True)) == 0
    out = capsys.readouterr().out
    assert "sk_live_secret" not in out
    assert "sk_l" + "*" * 10 in out


def test_show_includes_trade_bridge_target(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    _seed_config(home, "[jqtools]\ntrade_bridge = true\ntrade_bridge_vendor = qmt\n")
    assert tools_cmd.run_tools_show(_args()) == 0
    out = capsys.readouterr().out
    assert "jqtrade.py" in out
    assert "API_KEY" in out


def test_show_says_nothing_uploaded_when_all_off(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    _seed_config(home, "[jqtools]\nlog_sync = false\n")
    assert tools_cmd.run_tools_show(_args()) == 0
    assert "不会上传" in capsys.readouterr().out


# ===== config =====

def test_config_set_writes_value(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    code = tools_cmd.run_tools_config(_args(set_values=["feishu=true"]))
    assert code == 0
    assert jqtools.read_values()["feishu"] == "true"
    assert "已设置 jqtools.feishu" in capsys.readouterr().out


def test_config_set_accepts_prefixed_key(monkeypatch, tmp_path):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    assert tools_cmd.run_tools_config(_args(set_values=["jqtools.log_sync=false"])) == 0
    assert jqtools.read_values()["log_sync"] == "false"


def test_config_set_rejects_unknown_key(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    assert tools_cmd.run_tools_config(_args(set_values=["nope.key=1"])) == 1
    assert "未知配置项" in capsys.readouterr().out


def test_config_set_rejects_bad_bool(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    assert tools_cmd.run_tools_config(_args(set_values=["feishu=maybe"])) == 1
    assert "true/false" in capsys.readouterr().out


def test_config_requires_tty_without_set(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    monkeypatch.setattr(tools_cmd.sys.stdin, "isatty", lambda: False, raising=False)
    assert tools_cmd.run_tools_config(_args()) == 1
    assert "不是交互终端" in capsys.readouterr().out


def test_config_interactive_round_trip(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    answers = iter(["y", "y", "cli_demo", "sk_demo", "oc_demo", "", "n"])
    monkeypatch.setattr(tools_cmd.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert tools_cmd.run_tools_config(_args()) == 0
    values = jqtools.read_values()
    assert values["log_sync"] == "true"
    assert values["feishu"] == "true"
    assert values["feishu_app_id"] == "cli_demo"


# ===== upload --dry-run =====

def test_upload_dry_run_lists_plan_without_network(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    assert tools_cmd.run_tools_upload(_args(dry_run=True)) == 0
    out = capsys.readouterr().out
    assert "--dry-run" in out
    assert jqtools.BASE_LIBRARY in out


def test_upload_dry_run_fails_when_source_missing(monkeypatch, tmp_path):
    _setup_home(monkeypatch, tmp_path)
    libdir = _fake_libdir(monkeypatch, tmp_path)
    (libdir / jqtools.BASE_LIBRARY).unlink()
    assert tools_cmd.run_tools_upload(_args(dry_run=True)) == 1


def test_upload_dry_run_json(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    _fake_libdir(monkeypatch, tmp_path)
    assert tools_cmd.run_tools_upload(_args(dry_run=True, json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["plan"][0]["target"] == jqtools.BASE_LIBRARY


# ===== 常量脱敏 =====

def test_mask_constant_masks_secrets_only():
    masked = jqtools.mask_constant("FEISHU_APP_SECRET", "sk_live_secret")
    assert masked.startswith("sk_l")
    assert set(masked[4:]) == {"*"}
    assert len(masked) == len("sk_live_secret")
    assert jqtools.mask_constant("FEISHU_APP_ID", "cli_demo") == "cli_demo"
    assert jqtools.mask_constant("UNKNOWN_CONST", "whatever") == "whatever"
