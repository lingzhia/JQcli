"""core.setup_flow 的编排测试（不联网、不碰真实配置目录）。"""

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from api.result import ApiResult
from core import config as config_mod
from core import doctor, setup_flow


class FakeClient:
    """最小客户端：登录结果可配置，其余检查一律通过。"""

    def __init__(self, login_ok=True, login_error="", authenticated=True):
        self.login_ok = login_ok
        self.login_error = login_error
        self.authenticated = authenticated
        self.login_calls = 0

    def login(self):
        self.login_calls += 1
        if self.login_ok:
            return ApiResult.ok({"logged_in": True})
        return ApiResult.err(self.login_error)

    def check_auth_status(self):
        return ApiResult.ok({"authenticated": self.authenticated, "mode": "http"})

    def query_score(self):
        return ApiResult.ok(253)

    def list_strategies(self):
        return ApiResult.ok(["s1", "s2"])

    def list_research_files(self, path=""):
        return ApiResult.ok(["f1"])

    def list_community_posts(self, *args, **kwargs):
        return ApiResult.ok(["p1"])


class Recorder:
    """记录被问过什么，用于断言「非交互绝不提问」。"""

    def __init__(self, answers=None):
        self.answers = list(answers or [])
        self.messages = []

    def __call__(self, message):
        self.messages.append(message)
        return self.answers.pop(0) if self.answers else ""


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("JQCLI_HOME", str(tmp_path / "jqcli"))
    return tmp_path / "jqcli"


def _config_text() -> str:
    path = config_mod.config_path()
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


# ===== 非交互 =====

def test_noninteractive_without_credentials_never_prompts():
    prompt = Recorder()
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(interactive=False),
        client_factory=lambda: FakeClient(),
        prompt=prompt,
        prompt_password=prompt,
    )
    assert report.ready is False
    assert report.code == setup_flow.CODE_NEED_CREDENTIALS
    assert prompt.messages == []


def test_noninteractive_writes_account_and_skips_login():
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False,
            username="13800000000",
            password="secret",
            account_name="主力",
            do_login=False,
        ),
        prompt=Recorder(),
        prompt_password=Recorder(),
    )
    assert report.ready is True
    assert report.code == setup_flow.CODE_OK
    assert report.account["username"] == "138****0000"
    assert report.account["is_default"] is True

    text = _config_text()
    assert "13800000000" in text
    assert "secret" in text
    assert "name = 主力" in text


def test_password_is_not_echoed_in_report():
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="topsecret", do_login=False,
        ),
        prompt=Recorder(),
        prompt_password=Recorder(),
    )
    payload = str(report.to_dict())
    assert "topsecret" not in payload


def test_repeat_run_with_same_credentials_is_idempotent():
    opts = setup_flow.SetupOptions(
        interactive=False, username="13800000000", password="same", account_name="主力",
        do_login=False,
    )
    setup_flow.run_setup(opts, prompt=Recorder(), prompt_password=Recorder())
    first = _config_text()
    report = setup_flow.run_setup(opts, prompt=Recorder(), prompt_password=Recorder())
    assert report.ready is True
    assert "unchanged" in [s["detail"] for s in report.steps if s["id"] == "account"][0]
    assert _config_text() == first


def test_conflicting_account_requires_force():
    setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="old", do_login=False,
        ),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="new", do_login=False,
        ),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.ready is False
    assert report.code == setup_flow.CODE_CONFIG_INVALID
    assert "--force" in [s["detail"] for s in report.steps if s["id"] == "account"][0]


def test_force_overwrites_account():
    setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="old", do_login=False,
        ),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="new", force=True,
            do_login=False,
        ),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.ready is True
    assert "new" in _config_text()


def test_multiple_accounts_from_payload():
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False,
            accounts_from_file=[
                {"name": "a", "username": "13800000000", "password": "p1"},
                {"name": "b", "username": "13900000000", "password": "p2"},
            ],
            do_login=False,
        ),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.ready is True
    text = _config_text()
    assert "account_0" in text and "account_1" in text
    assert report.account["username"] == "139****0000"


# ===== 登录结果分类 =====

def test_login_success_leads_to_checks():
    client = FakeClient()
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="pw", force=True,
        ),
        client_factory=lambda: client,
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.ready is True
    assert client.login_calls == 1
    ids = [c["id"] for c in report.checks]
    assert "strategies_list" in ids
    assert "research_list" in ids


def test_login_failure_with_captcha_reports_need_captcha():
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="pw", force=True,
        ),
        client_factory=lambda: FakeClient(login_ok=False, login_error="需要输入验证码"),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.ready is False
    assert report.code == setup_flow.CODE_NEED_CAPTCHA
    assert report.next == "playwright install chromium"


def test_login_failure_with_wrong_password_reports_auth_failed():
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="pw", force=True,
        ),
        client_factory=lambda: FakeClient(login_ok=False, login_error="用户名或密码错误"),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.code == setup_flow.CODE_AUTH_FAILED


def test_login_failure_with_network_error_is_retryable():
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(
            interactive=False, username="13800000000", password="pw", force=True,
        ),
        client_factory=lambda: FakeClient(login_ok=False, login_error="连接超时"),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.code == setup_flow.CODE_TIMEOUT
    assert report.next == "jqcli setup --check"


# ===== 交互 =====

def test_interactive_prompts_for_missing_credentials():
    prompt = Recorder(["13800001111", "主力账号"])
    password = Recorder(["pwd123"])
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(interactive=True, do_login=False),
        prompt=prompt,
        prompt_password=password,
    )
    assert report.ready is True
    assert prompt.messages  # 确实问了
    assert "13800001111" in _config_text()


def test_interactive_stops_when_username_empty():
    prompt = Recorder(["", "名"])
    password = Recorder(["pwd"])
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(interactive=True, do_login=False),
        prompt=prompt,
        prompt_password=password,
    )
    assert report.code == setup_flow.CODE_NEED_CREDENTIALS


# ===== 只读体检 =====

def test_check_only_does_not_create_config():
    path = config_mod.config_path()
    report = setup_flow.run_setup(
        setup_flow.SetupOptions(interactive=False, check_only=True),
        client_factory=lambda: FakeClient(),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert not os.path.exists(path)
    assert report.ready is False
    assert report.code == setup_flow.CODE_CONFIG_INVALID


def test_check_only_reports_ok_when_everything_ready():
    config_mod.ensure_config_file()
    cfg, accounts, _ = config_mod.read_accounts_config()
    accounts, _, status, _ = config_mod.upsert_account(
        accounts, name="主力", username="13800000000", password="p")
    assert status == "created"
    config_mod.write_accounts_config(cfg, accounts, 0)

    report = setup_flow.run_setup(
        setup_flow.SetupOptions(interactive=False, check_only=True),
        client_factory=lambda: FakeClient(),
        prompt=Recorder(), prompt_password=Recorder(),
    )
    assert report.ready is True
    assert report.code == setup_flow.CODE_OK


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


def test_stage_env_marks_optional_issue_as_unverified(monkeypatch):
    """可选依赖缺失时，环境阶段行要降级为 ! 并把影响写进提示。"""
    results = [
        doctor.CheckResult("env_python", doctor.STATUS_OK, "Python 3.13", required=True),
        doctor.CheckResult(
            "env_chromium", doctor.STATUS_SKIPPED,
            "Chromium 未安装：浏览器模式不可用", required=False,
        ),
    ]
    monkeypatch.setattr(setup_flow.doctor, "run_checks", lambda *a, **k: results)
    report = setup_flow.SetupReport(interactive=False)
    assert setup_flow._stage_env(report) is True
    assert report.steps[-1]["status"] == "unverified"
    assert any("不可用" in w for w in report.warnings)


def test_stage_env_stays_ok_when_all_optional_present(monkeypatch):
    results = [doctor.CheckResult("env_python", doctor.STATUS_OK, "Python 3.13", required=True)]
    monkeypatch.setattr(setup_flow.doctor, "run_checks", lambda *a, **k: results)
    report = setup_flow.SetupReport(interactive=False)
    assert setup_flow._stage_env(report) is True
    assert report.steps[-1]["status"] == "ok"


def test_stage_checks_reports_optional_unavailable(monkeypatch):
    """自检阶段：必备项全过、可选项不可用时，要在汇总行点出来。"""
    results = [
        doctor.CheckResult("login", doctor.STATUS_OK, "登录态有效", required=True),
        doctor.CheckResult(
            "research_list", doctor.STATUS_UNVERIFIED,
            "HTTP 400；research 相关命令不可用", code="NETWORK_ERROR", required=False,
        ),
    ]
    monkeypatch.setattr(setup_flow.doctor, "run_checks", lambda *a, **k: results)
    report = setup_flow.SetupReport(interactive=False)
    setup_flow._stage_checks(
        report, setup_flow.SetupOptions(check_only=True), object(), [], 0,
    )
    step = report.steps[-1]
    assert step["status"] == "unverified"
    assert "可选 1 项不可用" in step["detail"]
