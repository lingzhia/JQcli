"""core.doctor 自检项的单元测试。

全部用假 client / 假环境，不联网、不碰真实 ~/.jqcli。
"""

import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from api.result import ApiResult
from core import config as config_mod
from core import doctor


class FakeResult:
    def __init__(self, success=True, data=None, error="", metadata=None):
        self.success = success
        self.data = data
        self.error = error
        self.metadata = metadata or {}


class FakeClient:
    """按属性配置返回值的最小 client。"""

    def __init__(self, **overrides):
        self.auth = overrides.get("auth", FakeResult(
            data={"authenticated": True, "mode": "http"}))
        self.score = overrides.get("score", FakeResult(data=253, metadata={"total": 415}))
        self.strategies = overrides.get("strategies", FakeResult(data=["a", "b", "c"]))
        self.research = overrides.get("research", FakeResult(data=["x", "y"]))
        self.community = overrides.get("community", FakeResult(data=[1, 2]))
        self.calls = []

    def check_auth_status(self):
        self.calls.append("check_auth_status")
        return self.auth

    def query_score(self):
        self.calls.append("query_score")
        return self.score

    def list_strategies(self):
        self.calls.append("list_strategies")
        return self.strategies

    def list_research_files(self, path=""):
        self.calls.append("list_research_files")
        return self.research

    def list_community_posts(self, *args, **kwargs):
        self.calls.append("list_community_posts")
        return self.community


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """每个用例一个独立的 ~/.jqcli。"""
    monkeypatch.setenv("JQCLI_HOME", str(tmp_path / "jqcli"))
    return tmp_path


# ===== 环境 =====

def test_check_python_passes_on_modern_interpreter():
    result = doctor.check_python(doctor.CheckContext())
    assert result.status == doctor.STATUS_OK
    assert result.value


def test_check_dependencies_lists_missing_module(monkeypatch):
    monkeypatch.setattr(doctor, "REQUIRED_MODULES", ("httpx", "definitely_not_a_module"))
    result = doctor.check_dependencies(doctor.CheckContext())
    assert result.status == doctor.STATUS_FAILED
    assert result.code == "MISSING_DEPENDENCY"
    assert "definitely_not_a_module" in result.detail


def test_check_user_dir_reports_unwritable_path(monkeypatch, tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("JQCLI_HOME", str(blocker))
    result = doctor.check_user_dir(doctor.CheckContext())
    assert result.status == doctor.STATUS_FAILED


def test_check_chromium_is_optional_when_missing(monkeypatch):
    monkeypatch.setattr(doctor, "chromium_installed", lambda: False)
    result = doctor.check_chromium(doctor.CheckContext())
    assert result.status == doctor.STATUS_SKIPPED
    assert result.required is False
    assert "playwright install chromium" in result.detail
    # 可选项缺失必须说清楚「什么功能不可用」，不能只报未安装
    assert "不可用" in result.detail
    assert "--browser" in result.detail


# ===== 配置与账号 =====

def test_check_config_file_fails_when_missing():
    result = doctor.check_config_file(doctor.CheckContext())
    assert result.status == doctor.STATUS_FAILED
    assert result.code == "CONFIG_INVALID"


def test_check_config_file_ok_after_template_created():
    config_mod.ensure_config_file()
    result = doctor.check_config_file(doctor.CheckContext())
    assert result.status == doctor.STATUS_OK


def test_check_account_fails_without_any_account():
    result = doctor.check_account(doctor.CheckContext(accounts=[], active_index=0))
    assert result.status == doctor.STATUS_FAILED
    assert result.code == "NEED_CREDENTIALS"


def test_check_account_fails_when_active_index_missing():
    accounts = [{"index": 2, "name": "a", "username": "13800000000", "password": "p"}]
    result = doctor.check_account(doctor.CheckContext(accounts=accounts, active_index=0))
    assert result.status == doctor.STATUS_FAILED
    assert result.code == "CONFIG_INVALID"


def test_check_account_masks_username():
    accounts = [{"index": 0, "name": "主力", "username": "13800001111", "password": "p"}]
    result = doctor.check_account(doctor.CheckContext(accounts=accounts, active_index=0))
    assert result.status == doctor.STATUS_OK
    assert "138****1111" in result.detail
    assert "13800001111" not in result.detail


# ===== 能力 =====

def test_check_login_ok_with_authenticated_client():
    ctx = doctor.CheckContext(client=FakeClient())
    assert doctor.check_login(ctx).status == doctor.STATUS_OK


def test_check_login_fails_with_unauthenticated_client():
    client = FakeClient(auth=FakeResult(
        data={"authenticated": False, "reason": "Cookie 文件不存在"}))
    result = doctor.check_login(doctor.CheckContext(client=client))
    assert result.status == doctor.STATUS_FAILED
    assert result.code == "AUTH_FAILED"


def test_check_login_skipped_without_client():
    result = doctor.check_login(doctor.CheckContext())
    assert result.status == doctor.STATUS_SKIPPED


def test_check_query_score_reports_both_numbers():
    client = FakeClient(score=FakeResult(data=253, metadata={"total": 415}))
    result = doctor.check_query_score(doctor.CheckContext(client=client))
    assert result.status == doctor.STATUS_OK
    assert "253" in result.value and "415" in result.value


def test_check_strategies_list_counts_items():
    client = FakeClient(strategies=FakeResult(data=[1, 2, 3, 4]))
    result = doctor.check_strategies_list(doctor.CheckContext(client=client))
    assert result.status == doctor.STATUS_OK
    assert result.value == "4 个策略"


def test_check_strategies_list_fails_required():
    client = FakeClient(strategies=FakeResult(success=False, error="boom"))
    result = doctor.check_strategies_list(doctor.CheckContext(client=client))
    assert result.status == doctor.STATUS_FAILED
    assert result.required is True


def test_check_research_list_counts_files():
    client = FakeClient(research=FakeResult(data=["a", "b"]))
    result = doctor.check_research_list(doctor.CheckContext(client=client))
    assert result.status == doctor.STATUS_OK
    assert result.required is False
    assert result.value == "2 个文件"


def test_check_research_list_failure_does_not_break_ready():
    """研究环境冷启动失败只算可选项问题，不影响 ready。"""
    client = FakeClient(research=FakeResult(success=False, error="HTTP 400"))
    result = doctor.check_research_list(doctor.CheckContext(client=client))
    assert result.status == doctor.STATUS_UNVERIFIED
    assert result.required is False
    assert "research 相关命令" in result.detail and "不可用" in result.detail
    assert doctor.required_failures([result]) == []
    assert doctor.warnings_of([result])


def test_run_checks_skips_client_checks_without_client():
    results = doctor.run_checks(doctor.CheckContext(), only=frozenset(doctor.NETWORK_CHECKS))
    assert len(results) == 4
    assert all(r.status == doctor.STATUS_SKIPPED for r in results)


def test_run_checks_full_adds_optional_items(tmp_path):
    client = FakeClient()
    ctx = doctor.CheckContext(client=client)
    results = doctor.run_checks(client and ctx, full=True)
    ids = {r.id for r in results}
    assert "community_latest" in ids
    assert "history_db" in ids


def test_run_with_timeout_marks_slow_check_unverified():
    def slow():
        time.sleep(0.5)
        return doctor.CheckResult("slow", doctor.STATUS_OK, "")

    result = doctor.run_with_timeout(slow, 0.05, "slow")
    assert result.status == doctor.STATUS_UNVERIFIED
    assert result.code == "TIMEOUT"


def test_run_with_timeout_passes_result_through_when_fast():
    def fast():
        return doctor.CheckResult("fast", doctor.STATUS_OK, "done")

    result = doctor.run_with_timeout(fast, 5, "fast")
    assert result.status == doctor.STATUS_OK


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


def test_check_history_db_optional_detail_explains_impact(tmp_path, monkeypatch):
    """历史库未生成时，输出要说明哪些命令暂时没有数据。"""
    monkeypatch.setattr("modules.history.db.get_db_path", lambda: str(tmp_path / "none.db"))
    result = doctor.check_history_db(doctor.CheckContext())
    assert result.status == doctor.STATUS_SKIPPED
    assert result.required is False
    assert "backtest history" in result.detail and "不可用" in result.detail


def test_check_community_latest_failure_explains_impact():
    client = FakeClient(community=FakeResult(success=False, error="HTTP 500"))
    result = doctor.check_community_latest(doctor.CheckContext(client=client))
    assert result.status == doctor.STATUS_UNVERIFIED
    assert "community 相关命令" in result.detail and "不可用" in result.detail
