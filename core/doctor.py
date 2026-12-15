"""doctor - ``jqcli setup`` 的自检项执行体。

每个 ``check_*`` 函数是纯执行体：读环境 / 调 client，返回 :class:`CheckResult`，
**不打印任何东西**。输出由 CLI 层决定，这样同一套检查既能给人类看，也能
被 ``--json`` 和测试直接消费。

检查分三档：

- 必备项（``required=True``）：全部通过才算 ``ready``
- 默认可选（``required=False``，默认也跑）：失败只记 warning。研究环境文件
  列表属于这一档 —— 它是用户明确要求自检覆盖的能力，但 Jupyter 冷启动慢，
  不能因为它没起来就把整个 setup 判为失败
- ``--full`` 追加项：社区最新帖、本地回测历史库

所有网络检查都带超时；超时记 ``unverified`` 而不是 ``failed``，因为「没等到」
和「明确坏掉」是两回事。
"""

from __future__ import annotations

import glob
import importlib
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field

from core import config as _config
from core import paths

#: 各状态取值，CLI 与 --json 共用
STATUS_OK = "ok"
STATUS_CREATED = "created"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"
STATUS_UNVERIFIED = "unverified"

#: 运行期依赖（import 名，不是包名）
REQUIRED_MODULES = ("httpx", "h2", "playwright", "cv2", "PIL", "ddddocr")

#: Python 最低版本
MIN_PYTHON = (3, 10)

#: 研究环境列表检查的默认超时（Jupyter 冷启动慢）
RESEARCH_TIMEOUT = 15.0


@dataclass
class CheckResult:
    """单项检查结果。"""

    id: str
    status: str
    detail: str = ""
    code: str = ""
    required: bool = True
    value: str = ""

    def to_dict(self) -> dict:
        data = {"id": self.id, "status": self.status, "detail": self.detail}
        if self.value:
            data["value"] = self.value
        return data


@dataclass
class CheckContext:
    """检查项共享的上下文。client 可能为 None（未登录 / --check 且无凭据）。"""

    client: object | None = None
    accounts: list = field(default_factory=list)
    active_index: int = 0
    timeout: float = 10.0


def _ok(check_id: str, detail: str = "", *, required: bool = True, value: str = "") -> CheckResult:
    return CheckResult(check_id, STATUS_OK, detail, required=required, value=value)


def _fail(check_id: str, detail: str, code: str, *, required: bool = True) -> CheckResult:
    return CheckResult(check_id, STATUS_FAILED, detail, code=code, required=required)


def _skip(check_id: str, detail: str, *, required: bool = True) -> CheckResult:
    return CheckResult(check_id, STATUS_SKIPPED, detail, required=required)


def _unverified(check_id: str, detail: str, code: str = "TIMEOUT", *, required: bool = True) -> CheckResult:
    return CheckResult(check_id, STATUS_UNVERIFIED, detail, code=code, required=required)


# ===== 环境 =====

def check_python(ctx: CheckContext) -> CheckResult:
    """Python 版本不低于 3.10。"""
    version = sys.version_info
    current = f"{version.major}.{version.minor}.{version.micro}"
    if (version.major, version.minor) >= MIN_PYTHON:
        return _ok("env_python", f"Python {current}", value=current)
    return _fail(
        "env_python",
        f"Python {current} 低于要求 {MIN_PYTHON[0]}.{MIN_PYTHON[1]}",
        "MISSING_DEPENDENCY",
    )


def check_dependencies(ctx: CheckContext) -> CheckResult:
    """运行期依赖是否齐全。"""
    missing = []
    for name in REQUIRED_MODULES:
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 - 任何导入失败都算缺依赖
            missing.append(name)
    if not missing:
        return _ok("env_dependencies", f"{len(REQUIRED_MODULES)} 个依赖可用",
                   value=str(len(REQUIRED_MODULES)))
    return _fail("env_dependencies", f"缺少依赖: {', '.join(missing)}", "MISSING_DEPENDENCY")


def _playwright_cache_dirs() -> list[str]:
    """Playwright 浏览器缓存目录候选。"""
    override = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if override and override != "0":
        return [os.path.expanduser(override)]
    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.path.join(home, "Library", "Caches", "ms-playwright"),
        os.path.join(home, ".cache", "ms-playwright"),
    ]
    if local:
        candidates.append(os.path.join(local, "ms-playwright"))
    return candidates


def chromium_installed() -> bool:
    """Playwright 的 Chromium 是否已下载（只看缓存目录，不启动浏览器）。"""
    for directory in _playwright_cache_dirs():
        try:
            if glob.glob(os.path.join(directory, "chromium*")):
                return True
        except OSError:
            continue
    return False


#: 可选依赖缺失时「哪些功能不可用」的统一表述——输出里必须让用户看到后果，
#: 只报「未安装」等于没说清楚影响面。
IMPACT_CHROMIUM = (
    "浏览器模式（--browser/--agent）、回测交易记录/持仓的浏览器抓取、"
    "auth update 的浏览器兜底均不可用（--cdp 另有系统 Chrome 前提，与此项无关）"
)
IMPACT_RESEARCH = "research 相关命令（列文件、上传、下载）不可用"
IMPACT_COMMUNITY = "community 相关命令不可用"
IMPACT_HISTORY = "backtest history 相关命令不可用（尚无本地数据，跑过一次回测后自动生成）"


def check_chromium(ctx: CheckContext) -> CheckResult:
    """Chromium 可用性（可选：只用 HTTP 模式时不需要）。"""
    if chromium_installed():
        return _ok("env_chromium", "Chromium 已安装", required=False)
    return CheckResult(
        "env_chromium", STATUS_SKIPPED,
        f"Chromium 未安装：{IMPACT_CHROMIUM}；需要时运行 playwright install chromium",
        required=False,
    )


def check_user_dir(ctx: CheckContext) -> CheckResult:
    """运行期数据目录可写。"""
    directory = paths.user_dir()
    try:
        paths.ensure(directory)
        probe = os.path.join(directory, ".write_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
    except OSError as exc:
        return _fail("env_user_dir", f"{directory} 不可写: {exc}", "MISSING_DEPENDENCY")
    return _ok("env_user_dir", directory, value=directory)


# ===== 配置 =====

def check_config_file(ctx: CheckContext) -> CheckResult:
    """配置文件存在且能被解析。"""
    path = _config.config_path()
    if not os.path.exists(path):
        return _fail("config_file", f"配置文件不存在: {path}", "CONFIG_INVALID")
    try:
        cfg = _config.read_accounts_config()[0]
    except Exception as exc:  # noqa: BLE001 - 解析失败一律视为配置无效
        return _fail("config_file", f"配置文件无法解析: {exc}", "CONFIG_INVALID")
    if _config.has_legacy_accounts(cfg):
        return CheckResult(
            "config_file", STATUS_OK,
            f"{path}（检测到旧格式账号，已按兼容方式读取）", value=path,
        )
    return _ok("config_file", path, value=path)


def check_account(ctx: CheckContext) -> CheckResult:
    """至少配置一个账号，且默认索引指向存在的账号。"""
    if not ctx.accounts:
        return _fail("account", "未配置任何账号", "NEED_CREDENTIALS")
    current = _config.find_account(ctx.accounts, index=ctx.active_index)
    if current is None:
        return _fail(
            "account",
            f"默认账号索引 {ctx.active_index} 不存在（已有: "
            f"{', '.join(str(a['index']) for a in ctx.accounts)}）",
            "CONFIG_INVALID",
        )
    name = current.get("name") or "未命名"
    return _ok(
        "account",
        f"{name} ({_config.mask_username(current.get('username', ''))})",
        value=str(len(ctx.accounts)),
    )


# ===== 能力 =====

def _client_missing(check_id: str, *, required: bool = True) -> CheckResult:
    return _skip(check_id, "未建立客户端，跳过（未登录）", required=required)


def check_login(ctx: CheckContext) -> CheckResult:
    """登录态是否有效。"""
    if ctx.client is None:
        return _client_missing("login")
    result = ctx.client.check_auth_status()
    if result.success and (result.data or {}).get("authenticated"):
        return _ok("login", "登录态有效")
    reason = result.error or (result.data or {}).get("reason") or "未认证"
    return _fail("login", f"登录态无效: {reason}", "AUTH_FAILED")


def check_query_score(ctx: CheckContext) -> CheckResult:
    """积分查询。"""
    if ctx.client is None:
        return _client_missing("query_score")
    result = ctx.client.query_score()
    if not result.success:
        return _fail("query_score", result.error or "查询失败", "NETWORK_ERROR")
    total = (result.metadata or {}).get("total")
    if total is not None and total != result.data:
        return _ok("query_score", "积分查询可用", value=f"可用 {result.data} / 总 {total}")
    return _ok("query_score", "积分查询可用", value=str(result.data))


def check_strategies_list(ctx: CheckContext) -> CheckResult:
    """策略列表（必备）。"""
    if ctx.client is None:
        return _client_missing("strategies_list")
    result = ctx.client.list_strategies()
    if not result.success:
        return _fail("strategies_list", result.error or "获取策略列表失败", "NETWORK_ERROR")
    items = result.data or []
    return _ok("strategies_list", "策略列表可用", value=f"{len(items)} 个策略")


def check_research_list(ctx: CheckContext) -> CheckResult:
    """研究环境文件列表（默认跑，可选；冷启动慢，超时不算失败）。"""
    if ctx.client is None:
        return _client_missing("research_list", required=False)
    result = ctx.client.list_research_files()
    if not result.success:
        return CheckResult(
            "research_list", STATUS_UNVERIFIED,
            f"{result.error or '研究环境暂不可用'}；{IMPACT_RESEARCH}",
            code="NETWORK_ERROR", required=False,
        )
    items = result.data or []
    return _ok("research_list", "研究环境文件列表可用",
               required=False, value=f"{len(items)} 个文件")


def check_community_latest(ctx: CheckContext) -> CheckResult:
    """社区最新帖（仅 --full）。"""
    if ctx.client is None:
        return _client_missing("community_latest", required=False)
    result = ctx.client.list_community_posts()
    if not result.success:
        return CheckResult("community_latest", STATUS_UNVERIFIED,
                           f"{result.error or '获取社区帖子失败'}；{IMPACT_COMMUNITY}",
                           code="NETWORK_ERROR", required=False)
    items = result.data or []
    return _ok("community_latest", "社区接口可用", required=False, value=f"{len(items)} 篇")


def check_history_db(ctx: CheckContext) -> CheckResult:
    """本地回测历史库（仅 --full）。"""
    from modules.history.db import get_db_path  # 延迟导入：避免无谓的模块加载

    path = get_db_path()
    if os.path.exists(path):
        return _ok("history_db", path, required=False, value=path)
    return CheckResult(
        "history_db", STATUS_SKIPPED,
        f"回测历史库尚未生成: {path}；{IMPACT_HISTORY}",
        required=False,
    )


# ===== 组装 =====

#: 默认自检项（顺序即输出顺序）
DEFAULT_CHECKS = (
    check_python,
    check_dependencies,
    check_chromium,
    check_user_dir,
    check_config_file,
    check_account,
    check_login,
    check_query_score,
    check_strategies_list,
    check_research_list,
)

#: --full 追加项
FULL_CHECKS = (
    check_community_latest,
    check_history_db,
)

#: 需要登录态才有意义的网络检查
NETWORK_CHECKS = frozenset({
    check_login, check_query_score, check_strategies_list, check_research_list,
})


#: 纯本地检查，不走超时（不涉及网络，不会卡住）
LOCAL_CHECKS = frozenset({
    check_python, check_dependencies, check_chromium,
    check_user_dir, check_config_file, check_account,
})


def _timeout_for(fn, ctx: CheckContext) -> float | None:
    """单项检查的超时秒数；None 表示不限时。"""
    if fn in LOCAL_CHECKS:
        return None
    if fn is check_research_list:
        return max(ctx.timeout, RESEARCH_TIMEOUT)
    return ctx.timeout


def run_with_timeout(fn, seconds: float | None, check_id: str) -> CheckResult:
    """在超时约束下执行单项检查；超时返回 unverified。"""
    if not seconds or seconds <= 0:
        return fn()
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(fn)
        return future.result(timeout=seconds)
    except FutureTimeoutError:
        return _unverified(check_id, f"超时（{seconds:g} 秒）")
    finally:
        executor.shutdown(wait=False)


def run_checks(
    ctx: CheckContext,
    *,
    full: bool = False,
    only: frozenset | set | None = None,
) -> list[CheckResult]:
    """按顺序跑检查项，返回结果列表（不抛异常）。

    Args:
        ctx: 检查上下文
        full: 是否追加 ``--full`` 的额外检查
        only: 只跑这批检查函数（None 表示全跑）
    """
    functions = list(DEFAULT_CHECKS) + (list(FULL_CHECKS) if full else [])
    if only is not None:
        functions = [fn for fn in functions if fn in only]
    results: list[CheckResult] = []
    for fn in functions:
        try:
            results.append(run_with_timeout(lambda fn=fn: fn(ctx), _timeout_for(fn, ctx), _check_id(fn)))
        except Exception as exc:  # noqa: BLE001 - 单项异常不该炸掉整个 setup
            results.append(_fail(_check_id(fn), f"检查异常: {exc}", "NETWORK_ERROR"))
    return results


def _check_id(fn) -> str:
    """从 check_xxx 推导 id，避免在超时兜底时拿不到结果。"""
    name = getattr(fn, "__name__", "check")
    return name[4:] if name.startswith("check_") else name


def required_failures(results: list[CheckResult]) -> list[CheckResult]:
    """必备项里未通过（failed / unverified）的条目。"""
    return [r for r in results
            if r.required and r.status in (STATUS_FAILED, STATUS_UNVERIFIED)]


def warnings_of(results: list[CheckResult]) -> list[str]:
    """可选检查项的问题说明。"""
    return [f"{r.id}: {r.detail}" for r in results
            if not r.required and r.status != STATUS_OK]
