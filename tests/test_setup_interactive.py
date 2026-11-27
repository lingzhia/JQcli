"""jqcli setup 的交互路径：判定 stdin 是否可提问，以及提问时怎么取密码。

提问函数全部替换成假实现，不会真的读终端。
"""

import argparse
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cli.commands import setup as setup_cmd
from core import config as config_mod


def _args(**overrides):
    base = dict(
        yes=False,
        username="",
        password="",
        password_stdin=False,
        account_name="",
        accounts_file=None,
        set_default=True,
        no_login=True,
        check=False,
        full=False,
        force=False,
        timeout=10.0,
        json=True,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("JQCLI_HOME", str(tmp_path / "jqcli"))
    monkeypatch.delenv(setup_cmd.PASSWORD_ENV, raising=False)
    return tmp_path / "jqcli"


# ===== 交互判定 =====

def test_yes_flag_forces_noninteractive(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert setup_cmd._is_interactive(_args(yes=True)) is False


def test_tty_without_yes_is_interactive(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert setup_cmd._is_interactive(_args()) is True


def test_non_tty_is_never_interactive(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert setup_cmd._is_interactive(_args()) is False


def test_broken_stdin_counts_as_noninteractive(monkeypatch):
    def boom():
        raise OSError("no tty")

    monkeypatch.setattr(sys.stdin, "isatty", boom)
    assert setup_cmd._is_interactive(_args()) is False


# ===== 密码来源优先级 =====

def test_password_stdin_wins(monkeypatch):
    monkeypatch.setenv(setup_cmd.PASSWORD_ENV, "from-env")
    monkeypatch.setattr(sys, "stdin", type("S", (), {"readline": lambda self: "from-stdin\n"})())
    assert setup_cmd._resolve_password(_args(password="from-flag", password_stdin=True)) == "from-stdin"


def test_env_password_used_when_no_stdin(monkeypatch):
    monkeypatch.setenv(setup_cmd.PASSWORD_ENV, "from-env")
    assert setup_cmd._resolve_password(_args(password="from-flag")) == "from-env"


def test_password_flag_is_last_resort():
    assert setup_cmd._resolve_password(_args(password="from-flag")) == "from-flag"


# ===== 交互式完整跑一遍 =====

def test_interactive_run_asks_user_and_writes_config(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    asked = []

    def fake_input(message=""):
        asked.append(message)
        if "手机号" in message:
            return "13800001111"
        if "名称" in message:
            return "主力"
        return ""

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "pw-from-tty")

    result = setup_cmd.run_setup_command(_args())
    out = capsys.readouterr().out

    assert result.success is True
    assert asked  # 确实问了
    assert '"ready": true' in out
    text = open(config_mod.config_path(), encoding="utf-8").read()
    assert "13800001111" in text
    assert "pw-from-tty" in text


def test_noninteractive_never_calls_input(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)

    def explode(*args, **kwargs):
        raise AssertionError("非交互路径不该提问")

    monkeypatch.setattr("builtins.input", explode)
    monkeypatch.setattr("getpass.getpass", explode)

    result = setup_cmd.run_setup_command(_args())
    capsys.readouterr()

    assert result.success is False
    assert not os.path.exists(config_mod.config_path())


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
