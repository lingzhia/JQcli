"""config 子命令与配置项清单的单元测试。

运行：python3 -m pytest tests/test_config_command.py -q
"""

import argparse
import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import config as config_mod  # noqa: E402
from core import config_spec  # noqa: E402
from core import jqtools  # noqa: E402
from cli.commands import config as config_cmd  # noqa: E402


def _setup_home(monkeypatch, tmp_path):
    monkeypatch.setenv("JQCLI_HOME", str(tmp_path))
    return tmp_path


def _seed_config(tmp_path, text=""):
    path = tmp_path / "config.ini"
    path.write_text(text, encoding="utf-8")
    return path


def _args(**kwargs):
    base = {"json": False, "mask": False, "verbose": False, "all": False}
    base.update(kwargs)
    return argparse.Namespace(**base)


# ===== 清单与校验 =====

def test_spec_covers_core_and_jqtools_keys():
    keys = {s.full_key for s in config_spec.all_settings()}
    assert "settings.active_index" in keys
    assert "settings.max_verification_attempts" in keys
    assert "paths.hk_img_path" in keys
    assert "transport.http_cookie" in keys
    assert "jqtools.log_sync" in keys
    assert "jqtools.feishu_app_secret" in keys
    assert "jqtools.trade_bridge_vendor" in keys
    assert "jqtools.qmt_api_key" in keys


def test_spec_has_no_duplicate_keys():
    keys = [s.full_key for s in config_spec.all_settings()]
    assert len(keys) == len(set(keys))


def test_spec_marks_secrets():
    secret_keys = {s.full_key for s in config_spec.all_settings() if s.secret}
    assert "jqtools.feishu_app_secret" in secret_keys
    assert "jqtools.qmt_api_key" in secret_keys
    assert "jqtools.ths_token" in secret_keys
    assert "jqtools.zx_token" in secret_keys
    assert "transport.http_cookie" in secret_keys
    assert "jqtools.feishu_app_id" not in secret_keys


def test_validate_int_rejects_text():
    setting = config_spec.find_setting("settings.active_index")
    value, error = config_spec.validate(setting, "abc")
    assert value == ""
    assert error


def test_validate_int_respects_minimum():
    setting = config_spec.find_setting("settings.active_index")
    assert config_spec.validate(setting, "-1")[1]
    assert config_spec.validate(setting, "2") == ("2", None)


def test_validate_bool_normalizes_variants():
    setting = config_spec.find_setting("jqtools.feishu")
    assert config_spec.validate(setting, "YES") == ("true", None)
    assert config_spec.validate(setting, "0") == ("false", None)
    assert config_spec.validate(setting, "maybe")[1]


def test_validate_choice_rejects_unknown():
    setting = config_spec.find_setting("jqtools.trade_bridge_vendor")
    assert config_spec.validate(setting, "qmt") == ("qmt", None)
    assert config_spec.validate(setting, "bad")[1]
    assert config_spec.validate(setting, "") == ("", None)


def test_mask_helper_hides_only_when_asked():
    """底层 mask() 的默认是隐藏；是否明文由 CLI 层（默认明文）决定。"""
    setting = config_spec.find_setting("jqtools.feishu_app_secret")
    assert config_spec.mask(setting, "supersecret") == "supe****"
    assert config_spec.mask(setting, "supersecret", show_secrets=True) == "supersecret"
    public = config_spec.find_setting("jqtools.feishu_app_id")
    assert config_spec.mask(public, "cli_abc") == "cli_abc"


def test_item_owner_maps_features_and_vendors():
    assert config_spec.item_owner("feishu_app_id") == ("feature", "feishu")
    assert config_spec.item_owner("qmt_server") == ("vendor", "qmt")
    assert config_spec.item_owner("log_sync") is None


# ===== CLI 行为 =====

def test_set_and_get_roundtrip(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    assert config_cmd.run_config_set(_args(key="settings.active_index", value="2")) == 0
    capsys.readouterr()
    assert config_cmd.run_config_get(_args(key="settings.active_index")) == 0
    out = capsys.readouterr().out
    assert "2" in out


def test_set_rejects_invalid_value(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    assert config_cmd.run_config_set(_args(key="settings.active_index", value="abc")) == 1
    assert "设置失败" in capsys.readouterr().out


def test_set_rejects_unknown_key(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    assert config_cmd.run_config_set(_args(key="nope.key", value="1")) == 1
    assert "未知配置项" in capsys.readouterr().out


def test_set_normalizes_bool(monkeypatch, tmp_path):
    _setup_home(monkeypatch, tmp_path)
    config_cmd.run_config_set(_args(key="jqtools.feishu", value="YES"))
    config, _, _ = config_mod.read_accounts_config()
    assert config.get("jqtools", "feishu") == "true"


def test_unset_restores_default(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    config_cmd.run_config_set(_args(key="settings.max_verification_attempts", value="9"))
    capsys.readouterr()
    assert config_cmd.run_config_unset(_args(key="settings.max_verification_attempts")) == 0
    config, _, _ = config_mod.read_accounts_config()
    assert not config.has_option("settings", "max_verification_attempts")


def test_config_file_permissions(monkeypatch, tmp_path):
    _setup_home(monkeypatch, tmp_path)
    config_cmd.run_config_set(_args(key="settings.active_index", value="1"))
    path = tmp_path / "config.ini"
    assert path.exists()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_list_json_lists_items_and_secret_flag(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    assert config_cmd.run_config_list(_args(json=True)) == 0
    out = capsys.readouterr().out
    assert '"items"' in out
    assert '"settings.active_index"' in out
    assert '"secret_shown": true' in out


def test_list_shows_secret_by_default_and_mask_hides(monkeypatch, tmp_path, capsys):
    """本机 CLI 默认直接显示明文，--mask 才隐藏。"""
    _setup_home(monkeypatch, tmp_path)
    config_cmd.run_config_set(_args(key="jqtools.feishu_app_secret", value="supersecret"))
    capsys.readouterr()
    config_cmd.run_config_list(_args())
    assert "supersecret" in capsys.readouterr().out
    config_cmd.run_config_list(_args(mask=True))
    assert "supersecret" not in capsys.readouterr().out


def test_account_fields_appear_when_account_exists(monkeypatch, tmp_path):
    home = _setup_home(monkeypatch, tmp_path)
    _seed_config(home, "[settings]\nactive_index = 0\n\n[account_0]\nname = 主力\nusername = 13800000000\npassword = pw123456\n")
    _, accounts, _ = config_mod.read_accounts_config()
    keys = {s.full_key for s in config_spec.all_settings(accounts)}
    assert "account_0.name" in keys
    assert "account_0.password" in keys
    password = config_spec.find_setting("account_0.password", accounts)
    assert password.secret


def test_account_set_writes_back(monkeypatch, tmp_path):
    home = _setup_home(monkeypatch, tmp_path)
    _seed_config(home, "[settings]\nactive_index = 0\n\n[account_0]\nname = 主力\nusername = 13800000000\npassword = pw123456\n")
    assert config_cmd.run_config_set(_args(key="account_0.name", value="备用")) == 0
    config, accounts, _ = config_mod.read_accounts_config()
    assert config.get("account_0", "name") == "备用"
    assert accounts[0]["username"] == "13800000000"


def test_account_unset_is_rejected(monkeypatch, tmp_path, capsys):
    home = _setup_home(monkeypatch, tmp_path)
    _seed_config(home, "[settings]\nactive_index = 0\n\n[account_0]\nname = 主力\nusername = 13800000000\npassword = pw123456\n")
    assert config_cmd.run_config_unset(_args(key="account_0.password")) == 1
    assert "不支持 unset" in capsys.readouterr().out


def test_edit_skips_disabled_features(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    answers = iter([""] * 20)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert config_cmd.run_config_edit(_args()) == 0
    out = capsys.readouterr().out
    # 飞书与交易桥默认关闭，正文里不应出现它们的配置项
    assert "jqtools.feishu_app_id" not in out
    assert "jqtools.qmt_server" not in out
    assert "已跳过未开启功能的配置项" in out


def test_path_reports_existing_file(monkeypatch, tmp_path, capsys):
    _setup_home(monkeypatch, tmp_path)
    config_cmd.run_config_set(_args(key="settings.active_index", value="1"))
    capsys.readouterr()
    assert config_cmd.run_config_path(_args(json=True)) == 0
    out = capsys.readouterr().out
    assert '"exists": true' in out
    assert "0o600" in out
