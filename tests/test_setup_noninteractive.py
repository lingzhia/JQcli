"""jqcli setup 的非交互路径：用真子进程验证不卡输入、退出码与 --json 结构。

这些用例专门守护「Agent 调用时绝不能停下来等 input」这条硬约束。
"""

import json
import os
import subprocess
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

TEMPLATE = os.path.join(_ROOT, "core", "config.ini.example")


def _run(args, home, *, stdin_text=None, timeout=60, extra_env=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = _ROOT
    env["JQCLI_HOME"] = str(home)
    env["PYTHONWARNINGS"] = "ignore"
    # 避免子进程读到本机真实账号
    for key in ("JQCLI_PASSWORD", "JQCLI_ACCOUNTS_FILE"):
        env.pop(key, None)
    if extra_env:
        env.update(extra_env)

    kwargs = {"input": stdin_text} if stdin_text is not None else {"stdin": subprocess.DEVNULL}
    return subprocess.run(
        [sys.executable, "-m", "cli", "setup", *args],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        **kwargs,
    )


def _read_config(home):
    path = os.path.join(str(home), "config.ini")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


@pytest.fixture()
def home(tmp_path):
    return tmp_path / "jqcli"


def test_no_args_non_tty_never_blocks_and_asks_for_credentials(home):
    proc = _run(["--json"], home)
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ready"] is False
    assert payload["code"] == "NEED_CREDENTIALS"
    assert payload["interactive"] is False
    # 不该顺手建出配置
    assert not os.path.exists(os.path.join(str(home), "config.ini"))


def test_check_mode_reports_invalid_config_on_clean_home(home):
    proc = _run(["--check", "--json"], home)
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["code"] == "CONFIG_INVALID"
    assert not os.path.exists(os.path.join(str(home), "config.ini"))


def test_yes_without_credentials_fails_fast(home):
    proc = _run(["--yes", "--json"], home)
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["code"] == "NEED_CREDENTIALS"


def test_password_stdin_configures_account_and_writes_config(home):
    proc = _run(
        ["--yes", "--no-login", "--json", "-u", "13800000000",
         "--account-name", "主力", "--password-stdin"],
        home,
        stdin_text="stdin-secret\n",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ready"] is True
    assert payload["code"] == "OK"
    assert payload["account"]["username"] == "138****0000"
    assert payload["account"]["is_default"] is True
    assert "stdin-secret" not in proc.stdout

    text = _read_config(home)
    assert "13800000000" in text
    assert "stdin-secret" in text


def test_password_env_var_is_used(home):
    proc = _run(
        ["--yes", "--no-login", "--json", "-u", "13800000000"],
        home,
        extra_env={"JQCLI_PASSWORD": "env-secret"},
    )
    assert proc.returncode == 0, proc.stderr
    assert "env-secret" in _read_config(home)


def test_second_run_is_idempotent(home):
    args = ["--yes", "--no-login", "--json", "-u", "13800000000",
            "--account-name", "主力", "--password-stdin"]
    assert _run(args, home, stdin_text="pw\n").returncode == 0
    first = _read_config(home)
    second = _run(args, home, stdin_text="pw\n")
    assert second.returncode == 0
    assert _read_config(home) == first


def test_conflicting_password_without_force_fails(home):
    assert _run(["--yes", "--no-login", "--json", "-u", "13800000000",
                 "--password-stdin"], home, stdin_text="old\n").returncode == 0
    proc = _run(["--yes", "--no-login", "--json", "-u", "13800000000",
                 "--password-stdin"], home, stdin_text="new\n")
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["code"] == "CONFIG_INVALID"


def test_accounts_file_json_with_stdin(home, tmp_path):
    accounts = {"accounts": [
        {"name": "a", "username": "13800000000", "password": "p1"},
        {"name": "b", "username": "13900000000", "password": "p2"},
    ], "default": "b"}
    proc = _run(["--yes", "--no-login", "--json", "--accounts-file", "-"],
                home, stdin_text=json.dumps(accounts))
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["account"]["username"] == "139****0000"
    text = _read_config(home)
    assert "account_0" in text and "account_1" in text


def test_invalid_accounts_file_reports_config_invalid(home, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json and not ini", encoding="utf-8")
    proc = _run(["--yes", "--no-login", "--json", "--accounts-file", str(bad)], home)
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["code"] == "CONFIG_INVALID"


def test_human_output_lists_steps(home):
    proc = _run(["--yes", "--no-login", "-u", "13800000000",
                 "--password-stdin"], home, stdin_text="pw\n")
    assert proc.returncode == 0, proc.stderr
    assert "环境" in proc.stdout
    assert "账号" in proc.stdout


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
