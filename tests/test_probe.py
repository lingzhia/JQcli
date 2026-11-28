"""probe 模块测试：归一化、基线读写、四类差异对照。

设计见 designs/11-browser-as-spec.md。全部离线，不访问网络、不启动浏览器。
"""

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from core import probe  # noqa: E402


# ------------------------------------------------------------------ 归一化


def test_normalize_path_drops_volatile_query():
    got = probe.normalize_path(
        "https://www.joinquant.com/a/b?token=abc&cate=3&ajax=1&_t=123"
    )
    assert got == "/a/b?cate=3"


def test_normalize_path_sorts_remaining_query():
    got = probe.normalize_path("/x?b=2&a=1")
    assert got == "/x?a=1&b=2"


def test_normalize_path_keeps_plain_path():
    assert probe.normalize_path("/view/user/floor") == "/view/user/floor"


def test_fields_from_body_dict_and_form_and_json():
    assert probe.fields_from_body({"b": 1, "a": 2}) == ("a", "b")
    assert probe.fields_from_body("a=1&b=2&a=3") == ("a", "b")
    assert probe.fields_from_body('{"x": 1}') == ("x",)
    assert probe.fields_from_body(None) == ()


def test_trace_step_key_and_roundtrip_dict():
    step = probe.TraceStep("post", "/credits/task/receiveCredits", ("appKey", "valideCode"))
    assert step.key == "POST /credits/task/receiveCredits"
    assert probe.TraceStep.from_dict(step.to_dict()) == step


def test_steps_from_har_filters_non_joinquant():
    entries = [
        {"request": {"method": "GET", "url": "https://cdn.example.com/x.js"}},
        {"request": {"method": "GET", "url": "https://www.joinquant.com/user/account/getUserInfo"}},
        {
            "request": {
                "method": "POST",
                "url": "https://www.joinquant.com/credits/task/receiveCredits?ajax=1",
                "postData": {"text": "appKey=k&valideCode=v&ruleKey=login"},
            }
        },
    ]
    steps = probe.steps_from_har(entries)
    assert [s.key for s in steps] == [
        "GET /user/account/getUserInfo",
        "POST /credits/task/receiveCredits",
    ]
    assert steps[1].fields == ("appKey", "ruleKey", "valideCode")


# ------------------------------------------------------------------ 基线读写


@pytest.fixture()
def probe_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(probe.PROBE_DIR_ENV, str(tmp_path))
    yield tmp_path
    monkeypatch.delenv(probe.PROBE_DIR_ENV, raising=False)


def test_save_and_load_baseline_roundtrip(probe_dir):
    steps = [
        probe.TraceStep("POST", "/common/verifyCode/validate", ()),
        probe.TraceStep("POST", "/credits/task/receiveCredits", ("appKey", "valideCode")),
    ]
    path = probe.save_baseline("run_score_task", steps, entry_url="https://x/y")
    assert os.path.exists(path)
    payload = json.load(open(path, encoding="utf-8"))
    assert payload["op"] == "run_score_task"
    assert payload["entry_url"] == "https://x/y"
    assert probe.load_baseline("run_score_task") == steps
    assert probe.baseline_recorded_at("run_score_task")


def test_load_missing_baseline_returns_empty(probe_dir):
    assert probe.load_baseline("nope") == []
    assert probe.baseline_recorded_at("nope") == ""


def test_load_corrupt_baseline_returns_empty(probe_dir):
    path = probe.baseline_path("broken")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert probe.load_baseline("broken") == []


# ------------------------------------------------------------------ 对照


SPEC = probe.ProbeSpec(
    op="demo",
    title="演示",
    entry_url="https://www.joinquant.com/a",
    steps=("打开 a",),
    signals=("POST /sig",),
)


def test_compare_detects_missing_and_extra():
    """missing 看规格信号；基线里有而实测没有的辅助请求不算缺失。"""
    baseline = [probe.TraceStep("POST", "/sig", ("k",)), probe.TraceStep("GET", "/aux", ())]
    actual = [probe.TraceStep("POST", "/sig", ("k",)), probe.TraceStep("GET", "/only-actual", ())]
    result = probe.compare("demo", actual, baseline=baseline, spec=SPEC)
    assert result.missing == []
    assert result.extra == []  # GET 噪声不报
    assert result.ok is True


def test_compare_flags_unexpected_post():
    baseline = [probe.TraceStep("POST", "/sig", ())]
    actual = [probe.TraceStep("POST", "/sig", ()), probe.TraceStep("POST", "/dangerous", ())]
    result = probe.compare("demo", actual, baseline=baseline, spec=SPEC)
    assert result.extra == ["POST /dangerous"]
    assert result.ok is True  # extra 只提示，不判失败


def test_compare_missing_follows_signals_not_baseline():
    baseline = [probe.TraceStep("POST", "/sig", ())]
    actual = [probe.TraceStep("GET", "/aux", ())]
    result = probe.compare("demo", actual, baseline=baseline, spec=SPEC)
    assert result.missing == ["POST /sig"]
    assert result.ok is False


def test_compare_detects_field_mismatch():
    baseline = [probe.TraceStep("POST", "/sig", ("appKey", "valideCode"))]
    actual = [probe.TraceStep("POST", "/sig", ("token", "valideCode"))]
    result = probe.compare("demo", actual, baseline=baseline, spec=SPEC)
    assert result.field_mismatch
    assert "appKey" in result.field_mismatch[0]
    assert result.ok is False


def test_compare_ignores_extra_fields():
    """HTTP 多带字段不算错（浏览器可能没带但服务端接受）"""
    baseline = [probe.TraceStep("POST", "/sig", ("k",))]
    actual = [probe.TraceStep("POST", "/sig", ("k", "x"))]
    result = probe.compare("demo", actual, baseline=baseline, spec=SPEC)
    assert result.field_mismatch == []
    assert result.ok is True


def test_compare_without_baseline_uses_signals():
    result = probe.compare("demo", [probe.TraceStep("GET", "/other", ())], baseline=[], spec=SPEC)
    assert "POST /sig" in result.missing
    assert result.ok is False


def test_compare_ok_when_all_signals_present():
    actual = [probe.TraceStep("POST", "/sig", ()), probe.TraceStep("GET", "/x", ())]
    result = probe.compare("demo", actual, baseline=[], spec=SPEC)
    assert result.ok is True
    assert result.summary().startswith("无基线")


def test_compare_order_hint_when_common_steps_reversed():
    baseline = [probe.TraceStep("POST", "/sig", ()), probe.TraceStep("GET", "/x", ())]
    actual = [probe.TraceStep("GET", "/x", ()), probe.TraceStep("POST", "/sig", ())]
    result = probe.compare("demo", actual, baseline=baseline, spec=SPEC)
    assert result.order_hint
    assert result.ok is True  # 顺序只提示，不判失败


def test_format_report_lists_all_sections():
    baseline = [probe.TraceStep("POST", "/sig", ("appKey",))]
    actual = [probe.TraceStep("POST", "/sig", ("token",)), probe.TraceStep("GET", "/extra", ())]
    result = probe.compare("demo", actual, baseline=baseline, spec=SPEC)
    text = probe.format_report(result, SPEC)
    assert "真实动作" in text
    assert "缺失" in text or "字段不符" in text
    assert "多余" in text


def test_to_json_contains_counts_and_actual():
    actual = [probe.TraceStep("POST", "/sig", ())]
    result = probe.compare("demo", actual, baseline=[], spec=SPEC)
    payload = probe.to_json(result, SPEC)
    assert payload["op"] == "demo"
    assert payload["ok"] is True
    assert payload["actual_count"] == 1
    assert payload["spec"]["entry_url"] == SPEC.entry_url


# ------------------------------------------------------------------ 规格注册表


def test_builtin_specs_have_actions_and_signals():
    assert probe.SPECS, "至少登记一个操作"
    for spec in probe.SPECS:
        assert spec.steps, f"{spec.op} 缺少人类动作记录"
        assert spec.entry_url.startswith("https://www.joinquant.com")


def test_find_spec_and_recordable_flag():
    spec = probe.find_spec("run_score_task")
    assert spec is not None and spec.recordable is True
    login = probe.find_spec("login_with_password")
    assert login is not None and login.recordable is False
    assert probe.find_spec("nope") is None


# ------------------------------------------------------------------ CLI


def test_cli_list_and_show(capsys, probe_dir):
    from cli.commands import probe as cmd

    assert cmd.run_probe_list(SimpleNamespace(json=False)) == 0
    out = capsys.readouterr().out
    assert "run_score_task" in out
    assert str(probe_dir) in out

    assert cmd.run_probe_show(SimpleNamespace(op="run_score_task", json=False)) == 0
    out = capsys.readouterr().out
    assert "入口:" in out and "关键请求" in out


def test_cli_show_unknown_op_returns_1(probe_dir, capsys):
    from cli.commands import probe as cmd

    assert cmd.run_probe_show(SimpleNamespace(op="nope", json=False)) == 1
    assert "未登记的规格" in capsys.readouterr().out


def test_cli_record_requires_yes(probe_dir, capsys):
    from cli.commands import probe as cmd

    code = cmd.run_probe_record(SimpleNamespace(op="run_score_task", yes=False, json=False))
    assert code == 1
    assert "--yes" in capsys.readouterr().out


def test_cli_record_rejects_non_recordable(probe_dir, capsys):
    from cli.commands import probe as cmd

    code = cmd.run_probe_record(SimpleNamespace(op="login_with_password", yes=True, json=False))
    assert code == 1
    assert "无法自动录制" in capsys.readouterr().out
