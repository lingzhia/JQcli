"""浏览器行为基线与 HTTP 实现的对照机制。

设计方案见 ``designs/11-browser-as-spec.md``。核心主张：浏览器实现是
**人类操作的可执行规格**，HTTP 实现是它的复刻；两者会随平台改版漂移，
所以规格必须能被机器校验，否则会腐烂成错误的标准。

本模块只做四件事：

- ``normalize_path``：把 URL 归一化成可比较的 ``METHOD path`` 形态
- ``TraceStep``：一次请求的可比较摘要（路径 + 请求体字段名）
- 基线读写：``probe/baselines/<op>.json``（进 git，规格变更即 diff）
- ``compare``：基线 vs 实测，产出 missing / extra / field / order 四类差异
"""

from __future__ import annotations

import datetime
import json
import os
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit

PROBE_DIR_ENV = "JQCLI_PROBE_DIR"
DEFAULT_BASELINE_DIR = "probe/baselines"

#: query 里这些参数每次请求都不同，不参与比较
VOLATILE_PARAMS = frozenset({"token", "ajax", "t", "_t", "_", "timestamp", "nonce", "ts"})

#: 请求体里这些字段的值每次不同，只比字段名不比值
VOLATILE_FIELDS = frozenset({"appSecret", "valideCode", "token", "csrfmiddlewaretoken"})


# --------------------------------------------------------------------- 归一化


def normalize_path(raw: str) -> str:
    """把 URL 或路径归一化成可比较形式（去掉易变 query，其余排序）。

    >>> normalize_path("https://www.joinquant.com/a/b?token=x&cate=3&ajax=1")
    '/a/b?cate=3'
    """
    if not raw:
        return ""
    parsed = urlsplit(raw)
    path = parsed.path or "/"
    if parsed.query:
        kept = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                if k not in VOLATILE_PARAMS]
        if kept:
            kept.sort()
            path = f"{path}?{urlencode(kept)}"
    return path


def fields_from_body(body) -> tuple[str, ...]:
    """从请求体里抽字段名（只看名字，不看值）。"""
    if not body:
        return ()
    if isinstance(body, dict):
        return tuple(sorted(str(k) for k in body))
    if isinstance(body, (bytes, bytearray)):
        try:
            body = body.decode("utf-8", "replace")
        except Exception:
            return ()
    if isinstance(body, str):
        text = body.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return tuple(sorted(str(k) for k in parsed))
            except ValueError:
                pass
        pairs = parse_qsl(text, keep_blank_values=True)
        if pairs:
            return tuple(sorted({k for k, _ in pairs}))
    return ()


@dataclass(frozen=True)
class TraceStep:
    """一次请求的可比较摘要。"""

    method: str
    path: str
    fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "method", self.method.upper())

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"

    def to_dict(self) -> dict:
        return {"method": self.method, "path": self.path, "fields": list(self.fields)}

    @classmethod
    def from_dict(cls, data: dict) -> "TraceStep":
        return cls(
            method=str(data.get("method") or "GET").upper(),
            path=str(data.get("path") or ""),
            fields=tuple(data.get("fields") or ()),
        )

    @classmethod
    def from_har(cls, entry: dict) -> "TraceStep":
        """从浏览器 HAR / recorder entry 构造。"""
        req = entry.get("request") or {}
        post = req.get("postData") or {}
        return cls(
            method=str(req.get("method") or "GET").upper(),
            path=normalize_path(str(req.get("url") or "")),
            fields=fields_from_body(post.get("text")),
        )

    @classmethod
    def from_call(cls, method: str, url: str, body=None) -> "TraceStep":
        """从 HTTP 侧的一次调用构造。"""
        return cls(
            method=str(method or "GET").upper(),
            path=normalize_path(url),
            fields=fields_from_body(body),
        )


def steps_from_har(entries) -> list[TraceStep]:
    """按记录顺序把 HAR entries 转成 TraceStep（只保留 joinquant XHR/fetch）。"""
    out: list[TraceStep] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        req = entry.get("request") or {}
        url = str(req.get("url") or "")
        if "joinquant.com" not in url and "joinquant.cn" not in url:
            continue
        out.append(TraceStep.from_har(entry))
    return out


# --------------------------------------------------------------------- 规格


@dataclass(frozen=True)
class ProbeSpec:
    """一个操作的人类动作记录 + 判定信号。

    ``steps`` 给人读（CLI 打印、代码评审时对照），不参与判定；
    ``signals`` 是必须出现的关键请求（``"POST /path"``），参与判定。
    """

    op: str
    title: str
    entry_url: str
    steps: tuple[str, ...]
    signals: tuple[str, ...] = ()
    side_effect: str = "无"
    #: 能否用 ``probe record`` 自动录制。登录流程发生在浏览器初始化内部，
    #: 无法在 BrowserTransport 层挂 recorder，因此标 False。
    recordable: bool = True
    #: JQClient 上的方法名（为空则与 op 相同）。登录的 client 方法叫 ``login``。
    client_method: str = ""

    @property
    def key(self) -> str:
        return self.op


BASE = "https://www.joinquant.com"

SPECS: tuple[ProbeSpec, ...] = (
    ProbeSpec(
        op="run_score_task",
        title="每日签到 + 阅读积分",
        entry_url=f"{BASE}/view/user/floor?type=creditsdesc",
        steps=(
            "打开积分页 /view/user/floor?type=creditsdesc（必须先访问，否则 getTaskInfo 返回「不合法的请求方式」）",
            "点「签到」卡片按钮 → 拖动拼图滑块 → 提交 /common/verifyCode/validate → 点「立即领取」",
            "点「浏览社区文章」的「去看看」→ 打开列表里的一篇详情页 → 滚动停留十余秒",
            "回积分页点「立即领取」（阅读任务）",
        ),
        signals=(
            "POST /common/verifyCode/validate",
            "POST /credits/task/receiveCredits",
            "POST /community/post/postView",
        ),
        side_effect="会真实签到并领取积分",
    ),
    ProbeSpec(
        op="login_with_password",
        title="账号密码登录（105 时补滑块）",
        entry_url=f"{BASE}/user/login/index",
        steps=(
            "打开登录页 /user/login/index（下发 acw_tc / PHP1SESSID2026 等 cookie）",
            "填账号密码，点登录 → POST /user/login/doLoginByText",
            "若返回 code=105（登录次数过多）→ 取拼图 → 拖滑块 → POST /common/verifyCode/validate",
            "拿 valideCode 重放同一个 doLoginByText 请求",
        ),
        signals=("POST /user/login/doLoginByText",),
        side_effect="会真实登录并刷新 cookies",
        recordable=False,
        client_method="login",
    ),
)


def find_spec(op: str) -> ProbeSpec | None:
    for spec in SPECS:
        if spec.op == op:
            return spec
    return None


# --------------------------------------------------------------------- 基线


def baseline_dir() -> str:
    """基线目录：仓库内 ``probe/baselines``。

    ``JQCLI_PROBE_DIR`` 覆盖的是 **probe 根目录**（基线落在其下的 ``baselines/``），
    便于把整套基线放到仓库外。
    """
    override = os.environ.get(PROBE_DIR_ENV)
    if override:
        return os.path.join(override, "baselines")
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(repo_root, *DEFAULT_BASELINE_DIR.split("/"))


def baseline_path(op: str) -> str:
    return os.path.join(baseline_dir(), f"{op}.json")


def save_baseline(op: str, steps: list[TraceStep], *, entry_url: str = "") -> str:
    """写基线，返回路径。父目录不存在时自动创建。"""
    path = baseline_path(op)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = {
        "op": op,
        "recorded_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "entry_url": entry_url,
        "steps": [s.to_dict() for s in steps],
    }
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return path


def load_baseline(op: str) -> list[TraceStep]:
    """读基线；不存在或损坏时返回空列表。"""
    path = baseline_path(op)
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return []
    return [TraceStep.from_dict(item) for item in payload.get("steps") or []]


def baseline_recorded_at(op: str) -> str:
    path = baseline_path(op)
    try:
        with open(path, encoding="utf-8") as fh:
            return str(json.load(fh).get("recorded_at") or "")
    except (OSError, ValueError):
        return ""


# --------------------------------------------------------------------- 对照


@dataclass
class ProbeResult:
    """对照结果。``missing`` / ``field_mismatch`` 任一非空即判定为失败。"""

    op: str
    baseline: list[TraceStep] = field(default_factory=list)
    actual: list[TraceStep] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    field_mismatch: list[str] = field(default_factory=list)
    order_hint: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.field_mismatch

    def summary(self) -> str:
        if not self.baseline:
            return ("无基线：只校验关键请求；先跑 probe record 才能做完整对照"
                    "（当日任务已完成时，签到/阅读请求本来就不会发出）")
        if self.ok:
            return f"一致（基线 {len(self.baseline)} 步 / 实测 {len(self.actual)} 步）"
        return (f"不一致：缺失 {len(self.missing)}、字段不符 {len(self.field_mismatch)}、"
                f"多余 {len(self.extra)}")


def compare(
    op: str,
    actual: list[TraceStep],
    *,
    baseline: list[TraceStep] | None = None,
    spec: ProbeSpec | None = None,
) -> ProbeResult:
    """把实测请求序列与基线（或规格信号）比对。

    Args:
        op: 操作名
        actual: HTTP 实现实际发出的请求
        baseline: 基线；None 时读取磁盘基线
        spec: 规格；None 时按 op 查找（用于 signals 判定）

    规则：
        - **missing 只看 ``spec.signals``**：关键请求必须出现。基线里还会有大量页面
          加载期的辅助 XHR（isLogin、config 等），按基线判缺失会满屏误报。
        - 无 spec 时退回「基线有而实测没有」。
        - extra：只提示实测多发的 **POST**（写操作才是风险点）；GET 噪声不报。
        - field_mismatch：同路径下基线字段集未被实测字段集覆盖。
        - order_hint：共有路径的相对顺序不一致（仅提示，不判失败）。
    """
    if baseline is None:
        baseline = load_baseline(op)
    if spec is None:
        spec = find_spec(op)

    result = ProbeResult(op=op, baseline=list(baseline), actual=list(actual))

    def counter_of(steps: list[TraceStep]) -> dict[str, int]:
        out: dict[str, int] = {}
        for s in steps:
            out[s.key] = out.get(s.key, 0) + 1
        return out

    base_count = counter_of(baseline)
    act_count = counter_of(actual)

    # 缺失：以「规格信号」为准。基线里混着页面加载的辅助 XHR，
    # 拿它当缺失判据会把 isLogin/config 之类全报成问题。
    if spec is not None:
        actual_keys = set(act_count)
        for signal in spec.signals:
            if signal not in actual_keys:
                result.missing.append(signal)
    elif baseline:
        for key, n in base_count.items():
            diff = n - act_count.get(key, 0)
            result.missing.extend([key] * max(0, diff))

    # 多余：只在有基线时才有意义；且只提示写操作（POST），
    # GET 里混着大量页面加载期的辅助请求，报出来只会淹没信号。
    if baseline:
        base_keys = {s.key for s in baseline}
        result.extra = sorted({s.key for s in actual if s.method == "POST" and s.key not in base_keys})

    # 字段集合：同一路径可能出现多次，取并集比较
    base_fields: dict[str, set[str]] = {}
    for s in baseline:
        base_fields.setdefault(s.key, set()).update(s.fields)
    act_fields: dict[str, set[str]] = {}
    for s in actual:
        act_fields.setdefault(s.key, set()).update(s.fields)
    for key, need in base_fields.items():
        if not need or key not in act_fields:
            continue
        lost = sorted(need - act_fields[key])
        if lost:
            result.field_mismatch.append(f"{key} 缺字段: {', '.join(lost)}")

    # 顺序提示：只在两者共有的路径上比对相对顺序
    common = [k for k in base_count if k in act_count] if baseline else []
    if len(common) > 1:
        base_order = [s.key for s in baseline if s.key in common]
        act_order = [s.key for s in actual if s.key in common]
        dedup_base = list(dict.fromkeys(base_order))
        dedup_act = list(dict.fromkeys(act_order))
        if dedup_base != dedup_act:
            result.order_hint.append("共有请求的相对顺序与基线不同（并发场景可能正常）")

    result.missing = sorted(set(result.missing))
    result.extra = sorted(set(result.extra))
    result.field_mismatch = sorted(set(result.field_mismatch))
    return result


def format_report(result: ProbeResult, spec: ProbeSpec | None = None) -> str:
    """人类可读的差异报告。"""
    lines: list[str] = []
    if spec is not None:
        lines.append(f"操作: {spec.op} — {spec.title}")
        lines.append(f"入口: {spec.entry_url}")
        lines.append(f"副作用: {spec.side_effect}")
        lines.append("真实动作:")
        for i, step in enumerate(spec.steps, 1):
            lines.append(f"  {i}. {step}")
        lines.append("")
    lines.append(f"结论: {result.summary()}")
    if result.missing:
        lines.append("")
        lines.append("缺失（浏览器发了、HTTP 没发，功能大概率不完整）:")
        lines.extend(f"  - {k}" for k in result.missing)
        lines.append("  提示: 若该操作当日已经完成（如已签到、已领取），对应请求本就不会发出，属正常")
    if result.field_mismatch:
        lines.append("")
        lines.append("字段不符（同路径但请求体字段对不上）:")
        lines.extend(f"  - {k}" for k in result.field_mismatch)
    if result.extra:
        lines.append("")
        lines.append("多余（HTTP 发了、浏览器没发，确认是否必要）:")
        lines.extend(f"  - {k}" for k in result.extra)
    if result.order_hint:
        lines.append("")
        lines.append("顺序提示:")
        lines.extend(f"  - {k}" for k in result.order_hint)
    return "\n".join(lines)


def to_json(result: ProbeResult, spec: ProbeSpec | None = None) -> dict:
    return {
        "op": result.op,
        "ok": result.ok,
        "summary": result.summary(),
        "spec": None if spec is None else {
            "title": spec.title,
            "entry_url": spec.entry_url,
            "steps": list(spec.steps),
            "signals": list(spec.signals),
            "side_effect": spec.side_effect,
        },
        "baseline_count": len(result.baseline),
        "actual_count": len(result.actual),
        "missing": result.missing,
        "extra": result.extra,
        "field_mismatch": result.field_mismatch,
        "order_hint": result.order_hint,
        "actual": [s.to_dict() for s in result.actual],
    }
