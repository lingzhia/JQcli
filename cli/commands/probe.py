"""jqcli probe — 浏览器规格录制与 HTTP 实现对照。

设计见 ``designs/11-browser-as-spec.md``：浏览器实现是「人类操作的可执行规格」，
HTTP 是它的复刻。``probe record`` 把真实浏览器的请求序列固化成基线；
``probe compare`` 跑一遍 HTTP 实现，与基线比对，暴露"实现偏离规格"的地方。
"""

from __future__ import annotations

import json

from core import probe


def _dump(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _fail(message: str) -> int:
    print(f"错误: {message}")
    return 1


# ------------------------------------------------------------------ list


def run_probe_list(args) -> int:
    rows = []
    for spec in probe.SPECS:
        recorded = probe.baseline_recorded_at(spec.op)
        rows.append(
            {
                "op": spec.op,
                "title": spec.title,
                "entry_url": spec.entry_url,
                "signal_count": len(spec.signals),
                "step_count": len(spec.steps),
                "baseline_at": recorded,
                "recordable": spec.recordable,
                "side_effect": spec.side_effect,
            }
        )
    if getattr(args, "json", False):
        _dump({"specs": rows, "baseline_dir": probe.baseline_dir()})
        return 0
    print(f"规格目录: {probe.baseline_dir()}")
    print("")
    for row in rows:
        state = f"基线 {row['baseline_at']}" if row["baseline_at"] else "无基线"
        print(f"  {row['op']}")
        print(f"    {row['title']}")
        print(f"    {state} · 关键请求 {row['signal_count']} 条 · 副作用: {row['side_effect']}")
    print("")
    print("用法: jqcli probe show <op> / record <op> / compare <op>")
    return 0


# ------------------------------------------------------------------ show


def run_probe_show(args) -> int:
    spec = probe.find_spec(getattr(args, "op", ""))
    if spec is None:
        available = ", ".join(s.op for s in probe.SPECS)
        return _fail(f"未登记的规格: {args.op or '(空)'}；可选: {available}")
    recorded = probe.baseline_recorded_at(spec.op)
    payload = {
        "op": spec.op,
        "title": spec.title,
        "entry_url": spec.entry_url,
        "steps": list(spec.steps),
        "signals": list(spec.signals),
        "side_effect": spec.side_effect,
        "recordable": spec.recordable,
        "baseline_at": recorded,
    }
    if getattr(args, "json", False):
        _dump(payload)
        return 0
    print(f"{spec.op} — {spec.title}")
    print(f"入口: {spec.entry_url}")
    print(f"副作用: {spec.side_effect}")
    print(f"基线: {recorded or '无'}")
    print("")
    print("真实动作:")
    for i, step in enumerate(spec.steps, 1):
        print(f"  {i}. {step}")
    print("")
    print("关键请求（HTTP 实现必须发出）:")
    for signal in spec.signals:
        print(f"  - {signal}")
    return 0


# ------------------------------------------------------------------ record


def run_probe_record(args) -> int:
    spec = probe.find_spec(getattr(args, "op", ""))
    if spec is None:
        available = ", ".join(s.op for s in probe.SPECS)
        return _fail(f"未登记的规格: {args.op or '(空)'}；可选: {available}")
    if not spec.recordable:
        return _fail(
            f"{spec.op} 无法自动录制（登录发生在浏览器初始化内部，抓取入口不在 BrowserTransport）。"
            f"可用 jqcli --browser --trace-network auth login 手工抓 HAR。"
        )

    from api.client import JQClient

    if not getattr(args, "yes", False):
        print(f"即将用真实浏览器执行「{spec.title}」")
        print(f"副作用: {spec.side_effect}")
        print("录制会真实改变账户状态，加 --yes 确认执行。")
        return 1

    client = JQClient(
        config_path="config.ini",
        account=getattr(args, "account", None),
        agent=True,          # 独立浏览器，不接管用户已开的 Chrome
        mode="browser",
    )
    with client:
        ready = client._ensure_browser()
        if not ready.success:
            return _fail(f"浏览器初始化失败: {ready.error}")
        browser = client._browser_transport
        if browser is None:
            return _fail("浏览器传输层未初始化")
        browser._trace_network = True
        browser._ensure_page()
        method = getattr(browser, spec.op, None)
        if method is None:
            return _fail(f"浏览器传输层没有 {spec.op} 方法")
        result = method()
        har_path = browser.dump_har()
        if not har_path:
            return _fail("没有录到任何 joinquant XHR/fetch 请求（HAR 为空）")
        with open(har_path, encoding="utf-8") as fh:
            har = json.load(fh)
        steps = probe.steps_from_har(har.get("log", {}).get("entries", []))
        print(f"（原始 HAR: {har_path}）")

    if not result.success:
        print(f"注意: 操作本身返回失败（{result.error}），基线仍按已发生的请求写入")
    if not steps:
        return _fail("没有录到任何 joinquant XHR/fetch 请求")
    path = probe.save_baseline(spec.op, steps, entry_url=spec.entry_url)
    payload = {"op": spec.op, "baseline": path, "steps": len(steps),
               "recorded_at": probe.baseline_recorded_at(spec.op)}
    if getattr(args, "json", False):
        _dump(payload)
    else:
        print(f"基线已写入: {path}（{len(steps)} 步）")
        for step in steps:
            print(f"  {step.key}" + (f"  fields={','.join(step.fields)}" if step.fields else ""))
    return 0


# ------------------------------------------------------------------ compare


def run_probe_compare(args) -> int:
    spec = probe.find_spec(getattr(args, "op", ""))
    if spec is None:
        available = ", ".join(s.op for s in probe.SPECS)
        return _fail(f"未登记的规格: {args.op or '(空)'}；可选: {available}")

    from api.client import JQClient

    if not getattr(args, "yes", False):
        print(f"即将用纯 HTTP 执行「{spec.title}」并与基线对照")
        print(f"副作用: {spec.side_effect}")
        print("加 --yes 确认执行。")
        return 1

    calls: list[probe.TraceStep] = []
    client = JQClient(
        config_path="config.ini",
        account=getattr(args, "account", None),
        mode="http",
    )
    with client:
        ready = client._ensure_http_client()
        if not ready.success:
            return _fail(f"HTTP 客户端初始化失败: {ready.error}")
        def tap(method, path, data, params):
            calls.append(probe.TraceStep.from_call(method, path, data))

        # 挂到 client 上，_ensure_http_client / _do_http_login 新建的 ApiClient 都会继承
        client._probe_tap = tap
        if client._http is not None:
            client._http._tap = tap
        try:
            client_method = spec.client_method or spec.op
            method = getattr(client, client_method, None)
            if method is None:
                return _fail(f"JQClient 没有 {client_method} 方法")
            result = method()
        finally:
            client._probe_tap = None
            if client._http is not None:
                client._http._tap = None

    outcome = probe.compare(spec.op, calls, spec=spec)
    if getattr(args, "json", False):
        _dump(probe.to_json(outcome, spec))
        return 0 if outcome.ok else 1
    print(probe.format_report(outcome, spec))
    print("")
    print("HTTP 实测请求:")
    for step in calls:
        print(f"  {step.key}" + (f"  fields={','.join(step.fields)}" if step.fields else ""))
    if not result.success:
        print("")
        print(f"注意: HTTP 实现返回失败（{result.error}）")
    print("")
    print(f"退出码: {0 if outcome.ok else 1}（missing/field 非空即 1）")
    return 0 if outcome.ok else 1


__all__ = [
    "run_probe_list",
    "run_probe_show",
    "run_probe_record",
    "run_probe_compare",
]
